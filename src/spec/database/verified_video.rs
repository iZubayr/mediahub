//! An uploaded file is only usable after independently confirming public access.
use super::*;
use crate::telegram::VideoCache;

fn public_video() -> Item {
    Item {
        identity: "B7".into(),
        ..video()
    }
}
fn muted_rendition() -> Item {
    Item {
        url: "https://edge.cdninstagram.com/muted.mp4?sig=fresh".into(),
        audible: Some(false),
        mp4_bytes: None,
        dimensions: None,
        ..public_video()
    }
}

async fn lookup(mut w: World, case: &str) -> Result<()> {
    let s = Source::parse(POST)?;
    let mut checked = public_video();
    let mut current = muted_rendition();
    match case {
        "unknown" => checked.audible = None,
        "muted" => checked.audible = Some(false),
        "no_header" => checked.mp4_bytes = None,
        "new_identity" => current.identity = "B8".into(),
        "expired_source" => current.expires = Some(now() - 1),
        "disabled" => w.config().file_ttl = 0,
        "provider" => current.url = "https://example.invalid/clip.mp4".into(),
        _ => {}
    }
    let key = w.app.cache_key(&s, &checked);
    w.app
        .put_file(
            &key,
            "verified-id",
            if case == "photo" { "photo" } else { "video" },
            60,
        )
        .await;
    if case == "expired_id" {
        w.sql("UPDATE mediahub_telegram_file_cache SET expires_at=now()-interval '1 second'")
            .await?;
    }
    if case == "legacy" {
        w.app
            .put_file(
                &w.app.versioned_key(&s, &current, "v4"),
                "legacy",
                "video",
                60,
            )
            .await;
    }
    let source = if case == "alias" {
        Source::post("p", "B7")?
    } else {
        s
    };
    match w.app.video_cache(&source, &current).await {
        VideoCache::Verified { key: found, id } => {
            assert!(matches!(case, "match" | "alias" | "legacy"));
            assert_eq!(key, found);
            assert_eq!(id, "verified-id");
        }
        _ => assert!(!matches!(case, "match" | "alias" | "legacy")),
    }
    Ok(())
}
db_cases! {lookup;
    confirmed_audio_survives_a_changed_signed_url("match");
    fresh_post_alias_uses_the_verified_reel("alias");
    confirmed_audio_beats_legacy_id("legacy");
    unverified_sound_requires_a_new_probe("unknown");
    a_muted_upload_cannot_skip_recovery("muted");
    missing_header_cannot_skip_recovery("no_header");
    a_different_video_requires_a_new_probe("new_identity");
    expired_sources_cannot_reuse_audio("expired_source");
    expired_ids_cannot_skip_inspection("expired_id");
    disabled_file_cache_requires_a_new_probe("disabled");
    a_different_origin_cannot_skip_inspection("provider");
    photo_rows_cannot_verify_video("photo");
}

async fn relay(w: World, case: &str) -> Result<()> {
    let s = Source::parse(POST)?;
    let alias = Source::post("p", "B7")?;
    let key = w.app.cache_key(&s, &public_video());
    w.app.put_file(&key, "full-audio", "video", 60).await;
    if case != "unauthorized" {
        // The short-lived public lookup cache is shared by the two URL forms.
        w.app
            .authorized_videos
            .put(alias.link(), muted_rendition(), 30);
    }
    if case == "invalidated" {
        w.app.invalidate_media(&s);
        assert!(w.app.authorized_videos.get(&alias.link()).is_none());
    }
    if case == "ambiguous" {
        w.reject("sendVideo", 502);
    }
    if case == "invalid_id" {
        w.reject("sendVideo", 400);
    }
    let ok = w.app.deliver(&job(USER)).await;
    if matches!(case, "invalidated" | "unauthorized") {
        assert!(!ok);
        assert!(w.calls("sendVideo").is_empty());
    } else {
        let video = w.one("sendVideo");
        assert_eq!(video["video"], "full-audio");
        assert_eq!(video["supports_streaming"], true);
        assert!(video["reply_markup"]["inline_keyboard"].is_array());
        assert_eq!(ok, case == "success");
        assert!(video["caption"].as_str().unwrap().contains(POST));
        assert!(w.app.metadata.get(&s.link()).is_none());
        assert_eq!(
            w.app.get_file(&key, 60).await.is_some(),
            case != "invalid_id"
        );
    }
    Ok(())
}
db_cases! {relay;
    saved_audio_avoids_a_second_provider_lookup("success");
    saved_file_does_not_grant_public_access("unauthorized");
    alias_invalidation_forces_reauthorization("invalidated");
    ambiguous_reply_does_not_start_another_upload("ambiguous");
    explicit_file_rejection_forgets_the_old_id("invalid_id");
}

#[cfg(unix)]
#[tokio::test]
#[ignore = "requires isolated TEST_DATABASE_URL"]
async fn fresh_public_lookup_before_verified_audio_and_denial_after_expiry() -> Result<()> {
    isolated(|mut w| async move {
        use std::os::unix::fs::PermissionsExt;
        let script=w._dir.path().join("source");
        let set = |data:&str|->Result<()> {
            std::fs::write(&script, format!("#!/bin/sh\nprintf '%s\\n' '{data}'\n"))?;
            std::fs::set_permissions(&script,std::fs::Permissions::from_mode(0o700))?;
            Ok(())
        };
        set(r#"{"id":"B7","video_url":"https://edge.cdninstagram.com/different.mp4","has_audio":false}"#)?;
        w.config().ytdlp=script.to_string_lossy().into_owned();
        w.config().resolve_ttl=0;
        let s=Source::parse(POST)?;
        let key=w.app.cache_key(&s,&public_video());
        w.app.put_file(&key,"known-audio","video",60).await;
        assert!(w.app.deliver(&job(USER)).await);
        assert_eq!(w.one("sendVideo")["video"],"known-audio");
        assert!(w.app.metadata.get(POST).is_none());
        w.clear();
        set(r#"{"availability":"private","id":"B7"}"#)?;
        assert!(!w.app.deliver(&job(USER)).await);
        assert!(w.calls("sendVideo").is_empty());
        Ok(())
    }).await
}
