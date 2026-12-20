use super::*;
use std::collections::HashSet;

const STORY: &str = "https://www.instagram.com/stories/author/123/";

async fn query(w: &World, input: &str, offset: &str) -> Result<Value> {
    let request = json!({"id":"q1","from":{"id":USER},"query":input,"offset":offset});
    w.app.handle(json!({"inline_query":request})).await?;
    let answer = w.one("answerInlineQuery");
    assert_eq!(answer["inline_query_id"], "q1");
    assert_eq!(answer["is_personal"], true);
    assert_eq!(answer["cache_time"], 0);
    assert!(w.calls("sendMessage").is_empty());
    Ok(answer)
}

async fn invalid(w: World, text: &str, offset: &str) -> Result<()> {
    let answer = query(&w, text, offset).await?;
    assert_eq!(answer["results"], json!([]));
    assert_eq!(answer["button"]["start_parameter"], "inline_help");
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_rate_minute").await?,
        0
    );
    Ok(())
}
db_cases! { invalid;
    no_link("","");
    invalid_host("https://unrelated.example/p/123/","");
    multiple_links("https://instagram.com/p/AA/ https://instagram.com/p/BB/","");
    ignore_pagination(POST,"next");
}

async fn media(
    w: World,
    link: &str,
    is_video: bool,
    identity: &str,
    cached: bool,
    use_file: bool,
) -> Result<()> {
    let src = Source::parse(link).unwrap();
    let clip = Item {
        identity: identity.into(),
        video: is_video,
        expires: src.story().then(|| now() + 300),
        ..video()
    };
    let kind = clip.kind();
    if cached {
        w.app
            .put_file(&w.app.cache_key(&src, &clip), "file-123", kind, 300)
            .await;
    }
    w.app.metadata.put(link.into(), vec![clip.clone()], 60);
    let answer = query(&w, link, "").await?;
    let results = answer["results"].as_array().unwrap();
    assert_eq!(results.len(), 1);
    let v = &results[0];
    assert_eq!(v["type"], kind);
    assert_eq!(v["parse_mode"], "HTML");
    assert!(v["caption"].as_str().unwrap().contains(link));
    assert!(!v.to_string().contains("cdninstagram.com"));
    if use_file {
        assert_eq!(v[format!("{kind}_file_id")], "file-123");
        assert!(v.get("thumbnail_url").is_none());
        assert!(v.get(format!("{kind}_url")).is_none());
    } else {
        assert!(v.get(format!("{kind}_file_id")).is_none());
        let url = v[format!("{kind}_url")].as_str().unwrap();
        let prefix = format!("{}/inline/media/", w.app.cfg.base);
        let (token, file) = url.strip_prefix(&prefix).unwrap().split_once('/').unwrap();
        assert_eq!(file, if is_video { "video.mp4" } else { "photo.jpg" });
        assert_eq!(v["thumbnail_url"], format!("{prefix}{token}/thumbnail.jpg"));
        assert_eq!(w.app.tickets.get(token).unwrap().item.url, clip.url);
        if is_video {
            assert_eq!(v["mime_type"], "video/mp4");
        }
    }
    Ok(())
}
db_cases! { media;
    video_ticket(POST,true,"123",false,false);
    photo_ticket(POST,false,"123",false,false);
    cached_video(POST,true,"123",true,true);
    cached_photo(POST,false,"123",true,true);
    story_with_identity(STORY,true,"123",true,true);
    anonymous_story_ignores_file_id(STORY,true,"",true,false);
}

async fn bulk(w: World, items: usize, expected: usize) -> Result<()> {
    w.app.metadata.put(POST.into(), vec![video(); items], 60);
    let answer = query(&w, POST, "").await?;
    let rows = answer["results"].as_array().unwrap();
    assert_eq!(rows.len(), expected);
    let ids: HashSet<_> = rows.iter().map(|v| v["id"].as_str().unwrap()).collect();
    assert_eq!(ids.len(), expected);
    assert!(ids.iter().all(|s| s.len() <= 64));
    for (i, row) in rows.iter().enumerate() {
        assert_eq!(row["title"], format!("Instagram: Video {}", i + 1));
    }
    Ok(())
}
db_cases! { bulk;
    stable_index_for_each_position(3,3);
    telegram_result_limit(51,50);
}

async fn blocked(w: World, subscription: bool) -> Result<()> {
    w.app.metadata.put(POST.into(), vec![video()], 60);
    if subscription {
        w.sql("INSERT INTO mediahub_force_sub_channels(chat_ref,added_by) VALUES ('@news',43)")
            .await?;
        w.reply("getChatMember", json!({"status":"left"}));
    } else {
        w.app.settings.put("daily_download_limit".into(), 1, 60);
        assert_eq!(w.app.rate(USER, 1).await?, None);
    }
    let answer = query(&w, POST, "").await?;
    assert_eq!(answer["results"], json!([]));
    assert_eq!(answer["button"]["text"], "Botda yuklash");
    assert_eq!(
        w.count("SELECT COALESCE(sum(count),0) FROM mediahub_rate_daily")
            .await?,
        if subscription { 0 } else { 1 }
    );
    Ok(())
}
db_cases! { blocked;
    missing_membership(true);
    daily_limit(false);
}

async fn deeplink(w: World, user: i64) -> Result<()> {
    w.app.metadata.put(POST.into(), vec![video()], 60);
    let answer = query(&w, POST, "").await?;
    let param = answer["button"]["start_parameter"].as_str().unwrap();
    assert!(param.starts_with("inline_") && param != "inline_help");
    assert_eq!(
        w.app.pending.get(&format!("{USER}:{param}")).as_deref(),
        Some(POST)
    );
    w.text(user, &format!("/start {param}")).await?;
    let url: Option<String> = sqlx::query_scalar("SELECT source_url FROM mediahub_jobs")
        .fetch_optional(w.db())
        .await?;
    assert_eq!(url.as_deref(), (user == USER).then_some(POST));
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_source_messages")
            .await?,
        0
    );
    Ok(())
}
db_cases! { deeplink;
    inline_to_private_chat(USER);
    another_user_cannot_redeem(77);
}
