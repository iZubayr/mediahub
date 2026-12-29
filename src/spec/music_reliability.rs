use super::*;

#[test]
fn useful_sample_windows_for_short_and_long_reels() {
    assert!(retry_offsets(Some(9.)).is_empty());
    assert_eq!(retry_offsets(Some(17.4)), vec![5]);
    assert_eq!(retry_offsets(Some(24.73)), vec![12, 6]);
    assert_eq!(retry_offsets(Some(120.)), vec![12, 80]);
    assert_eq!(retry_offsets(None), vec![12]);
}

#[tokio::test]
async fn signed_reel_controls_are_private_and_survive_restart() {
    let app = crate::regressions::app();
    let other = crate::regressions::app();
    let src = Source::post("reel", &format!("DbA_XYZ9876{}", "x".repeat(28))).unwrap();
    let keyboard = app.video_buttons(41, &src, 0, true);
    assert!(!keyboard.to_string().contains(&src.code));
    let message = json!({"caption_entities":[{"type":"text_link","url":src.link()}]});
    let rows = keyboard["inline_keyboard"].as_array().unwrap();
    let keys: Vec<_> = rows.iter().flat_map(|r| r.as_array().unwrap()).collect();
    assert_eq!(keys.len(), 2);
    for key in keys {
        let data = key["callback_data"].as_str().unwrap();
        assert!(data.len() <= 64);
        assert!(app.button_target(42, data, &message).is_none());
        assert!(other.button_target(41, data, &Value::Null).is_none());
        for (service, m) in [(&app, &Value::Null), (&other, &message)] {
            let (kind, found, i) = service.button_target(41, data, m).unwrap();
            assert_eq!(found, src);
            assert_eq!(i, 0);
            assert_eq!(kind, data.starts_with("music:find:"));
        }
    }
    assert!(
        app.button_target(41, &format!("music:find:reel:{}:0", src.code), &message)
            .is_none()
    );
    assert!(
        other
            .button_target(41, "audio:post:link:abc", &message)
            .is_none()
    );
}
#[tokio::test]
async fn only_audio_controls_for_audible_video() {
    let app = crate::regressions::app();
    let src = Source::post("p", "X03").unwrap();
    assert!(app.video_buttons(41, &src, 5, false).is_null());
    let keyboard = app.video_buttons(41, &src, 5, true);
    assert!(!keyboard.to_string().contains("audio:file"));
    let (_, s, i) = app
        .button_target(41, "audio:post:p:X03:5", &Value::Null)
        .unwrap();
    assert_eq!(s, src);
    assert_eq!(i, 5);
    assert!(
        app.button_target(41, "audio:file:p:X03:5", &Value::Null)
            .is_none()
    );
}
#[test]
fn youtube_refusal_does_not_erase_a_successful_match() {
    let refusal = classify("ERROR: [youtube] Sign in to confirm you’re not a bot.");
    assert_ne!(refusal, Problem::Login);
    assert_eq!(
        refusal,
        classify("ERROR: [youtube] aBc_1234-fG: Sign in to confirm you're not a bot.")
    );
    assert_ne!(
        refusal,
        classify("ERROR: [youtube] Sign in to confirm your age")
    );
    assert_ne!(refusal, classify("ERROR: [instagram] login required"));
    assert!(!provider_blocked(&anyhow::Error::new(Problem::Login)));
    assert!(provider_blocked(&anyhow::Error::new(refusal)));
    assert!(provider_blocked(&anyhow::Error::new(Problem::Limited)));
    assert!(!provider_blocked(&anyhow::Error::new(Problem::Missing)));
    let link = listen_link(Some("aBc_1234-fG"), "Ab & cd", "Foo?");
    assert_eq!(link, "https://www.youtube.com/watch?v=aBc_1234-fG");
    let query = listen_link(Some("invalid?token"), "Kel & Bil", "A+B");
    let url = url::Url::parse(&query).unwrap();
    assert_eq!(url.host_str(), Some("www.youtube.com"));
    assert_eq!(url.query_pairs().next().unwrap().1, "A+B - Kel & Bil");
}

#[cfg(unix)]
#[tokio::test]
async fn youtube_refusal_is_per_song_and_cached_search_is_independent() -> Result<()> {
    use std::{fs, os::unix::fs::PermissionsExt, sync::Arc};
    let dir = tempfile::tempdir_in("/tmp")?;
    let tool = dir.path().join("fixture");
    fs::write(
        &tool,
        r#"#!/bin/sh
case "$*" in
    *--flat-playlist*)
        echo '{"entries":[{"duration":184,"id":"aaaaaaaaaaa","title":"Test - Evening (acoustic live)"},{"duration":117,"id":"bbbbbbbbbbb","title":"Test - Evening (acoustic live)"}]}'
        exit 0;;
esac
case "$*" in
    *aaaaaaaaaaa) echo 'ERROR: [youtube] Sign in to view this video' >&2;;
    *) echo 'ERROR: [youtube] Sign in to confirm you are not a bot.' >&2;;
esac
exit 1
"#,
    )?;
    fs::set_permissions(&tool, fs::Permissions::from_mode(0o700))?;
    let mut app = crate::regressions::app();
    let inner = Arc::get_mut(&mut app.0).unwrap();
    inner.cfg.ytdlp = tool.to_string_lossy().into_owned();
    inner.cfg.temp = dir.path().into();
    inner.cfg.ram_temp = false;
    for k in ["music_full_concurrency", "audio_concurrency"] {
        inner.settings.put(k.into(), 5, 120);
    }
    let song = json!({"title":"Evening (acoustic live)","artist":"Test","id":"44"});
    let key = hash(format!(
        "song:v1:{}:{}:{}",
        app.cfg.bot, app.cfg.verify, song["id"]
    ));
    for (turn, attempts) in [(0, 2), (1, 0), (2, 2), (3, 1)] {
        if turn >= 2 {
            app.denied_songs.remove(&key);
        }
        if turn == 3 {
            app.youtube_matches
                .put(key.clone(), vec!["bbbbbbbbbbb".into()], 60);
        }
        let mut best = None;
        let mut t = Timing::new();
        let e = app.song(42, &song, 0, &mut t, &mut best).await.unwrap_err();
        assert_eq!(e.downcast_ref(), Some(&Problem::YoutubeSignIn));
        assert_eq!(t.attempts, attempts);
        assert_eq!(t.denial_hit, turn == 1);
        assert_eq!(t.youtube_hit, turn >= 2);
        assert_eq!(best.as_deref(), Some("bbbbbbbbbbb"));
        assert!(!t.delivered());
    }
    Ok(())
}
